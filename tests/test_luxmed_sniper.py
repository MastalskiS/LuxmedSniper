import datetime
import inspect
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
import yaml

from luxmed_sniper import (
    Appointment,
    DoctorLocator,
    Luxmed,
    LuxMedSniper,
    LuxmedSniperError,
    work,
)


def _make_sniper_without_init(config: dict) -> LuxMedSniper:
    """Create a LuxMedSniper instance bypassing __init__ (no network login)."""
    sniper = LuxMedSniper.__new__(LuxMedSniper)
    sniper.config = config
    sniper.notification_providers = []
    return sniper


def _make_appointment() -> Appointment:
    return Appointment(
        AppointmentDate=datetime.datetime(2026, 5, 10, 9, 30, tzinfo=ZoneInfo("Europe/Warsaw")),
        clinic_id=42,
        ClinicPublicName="LX Warszawa - Centrum",
        DoctorName="lek. Jan Kowalski",
        service_id=7409,
    )


def _make_locator() -> DoctorLocator:
    return DoctorLocator.model_validate({"id": "1*7409*-1*-1", "name": "Pediatra"})


class TestDoctorLocator:
    def test_parses_wildcards(self) -> None:
        locator = DoctorLocator.model_validate({"id": "1*7409*-1*-1", "name": "Pediatra"})
        assert locator.city_id == "1"
        assert locator.service_id == "7409"
        assert locator.clinic_ids == []
        assert locator.doctor_ids == []
        assert locator.name == "Pediatra"
        assert locator.enabled is True

    def test_parses_specific_ids_and_merges_config_facilities(self) -> None:
        locator = DoctorLocator.model_validate(
            {"id": "1*7409*10,20*30,40", "enabled": False},
            context={"luxmedsniper_config": {"facilities_ids": [99]}},
        )
        assert locator.clinic_ids == [10, 20, 99]
        assert locator.doctor_ids == [30, 40]
        assert locator.name == "1*7409*10,20*30,40"
        assert locator.enabled is False

    def test_invalid_id_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="doctor_locator.id must have format"):
            DoctorLocator.model_validate({"id": "1*7409"})


class TestLuxmedCredentialsModel:
    def test_accepts_login(self) -> None:
        creds = Luxmed(login="user@example.com", password="secret")
        assert creds.login == "user@example.com"

    def test_accepts_deprecated_email(self) -> None:
        creds = Luxmed(email="user@example.com", password="secret")
        assert creds.login == "user@example.com"

    def test_rejects_both_or_neither(self) -> None:
        with pytest.raises(ValueError, match="Provide exactly one"):
            Luxmed(password="secret")
        with pytest.raises(ValueError, match="Provide exactly one"):
            Luxmed(login="a", email="b", password="secret")


class TestConfigurationLoading:
    def test_loads_and_merges_multiple_files(self, tmp_path: Path) -> None:
        file_a = tmp_path / "a.yaml"
        file_b = tmp_path / "b.yaml"
        file_a.write_text(yaml.safe_dump({"luxmed": {"login": "u"}, "misc": {"notifydb": "a.db"}}), encoding="utf-8")
        file_b.write_text(yaml.safe_dump({"luxmed": {"password": "p"}}), encoding="utf-8")

        merged = LuxMedSniper._load_configuration([str(file_a), str(file_b)])
        assert merged == {"luxmed": {"login": "u", "password": "p"}, "misc": {"notifydb": "a.db"}}

    def test_conflicting_keys_raise_error(self, tmp_path: Path) -> None:
        file_a = tmp_path / "a.yaml"
        file_b = tmp_path / "b.yaml"
        file_a.write_text(yaml.safe_dump({"misc": {"notifydb": "a.db"}}), encoding="utf-8")
        file_b.write_text(yaml.safe_dump({"misc": {"notifydb": "b.db"}}), encoding="utf-8")

        with pytest.raises(LuxmedSniperError, match="Conflict"):
            LuxMedSniper._load_configuration([str(file_a), str(file_b)])

    def test_default_configuration_files_is_single_filename_tuple(self) -> None:
        default = inspect.signature(LuxMedSniper.__init__).parameters["configuration_files"].default
        assert default == ("luxmed_sniper.yaml",)


class TestNotifyDatabase:
    def test_add_and_check_known_appointment(self, tmp_path: Path) -> None:
        db_path = tmp_path / "notifications.db"
        sniper = _make_sniper_without_init({"misc": {"notifydb": str(db_path)}})
        appointment = _make_appointment()

        assert sniper._is_already_known(appointment) is False
        sniper._add_to_database(appointment)
        assert sniper._is_already_known(appointment) is True

    def test_default_yaml_notifydb_template_supported(self, tmp_path: Path) -> None:
        config = yaml.safe_load(Path("luxmed_sniper.yaml").read_text(encoding="utf-8"))
        config["luxmed"]["email"] = "jan@example.com"
        config["misc"]["notifydb_template"] = str(tmp_path / "notifications-{email}.db")
        sniper = _make_sniper_without_init(config)

        appointment = _make_appointment()
        assert sniper._is_already_known(appointment) is False
        sniper._add_to_database(appointment)
        assert (tmp_path / "notifications-jan@example.com.db").exists()
        assert sniper._is_already_known(appointment) is True

    def test_missing_notifydb_config_raises_error(self) -> None:
        sniper = _make_sniper_without_init({"misc": {}})
        with pytest.raises(LuxmedSniperError, match="Missing misc.notifydb"):
            sniper._get_notifydb_path()


class TestNotificationFormatting:
    def test_format_message_combines_locator_and_appointment(self) -> None:
        rendered = LuxMedSniper._format_message(
            "{name} - {AppointmentDate} at {ClinicPublicName} - {DoctorName}",
            _make_locator(),
            _make_appointment(),
        )
        assert rendered.startswith("Pediatra - 2026-05-10 09:30:00+02:00 at LX Warszawa - Centrum - lek. Jan Kowalski")

    def test_pushover_supports_locator_name_in_template(self) -> None:
        config = {
            "luxmedsniper": {"notification_provider": ["pushover"]},
            "pushover": {
                "user_key": "u",
                "api_token": "t",
                "title": "New visit",
                "message_template": "{name} - {AppointmentDate} at {ClinicPublicName} - {DoctorName}",
            },
        }
        sniper = _make_sniper_without_init(config)
        providers = sniper._setup_providers()

        mock_response = MagicMock(status_code=200)
        with patch("luxmed_sniper.requests.post", return_value=mock_response) as mock_post:
            providers[0](_make_locator(), _make_appointment())

        assert "Pediatra" in mock_post.call_args.kwargs["data"]["message"]

    def test_ntfy_supports_locator_name_in_template_and_checks_status(self) -> None:
        config = {
            "luxmedsniper": {"notification_provider": ["ntfy"]},
            "ntfy": {
                "topic": "luxmed-test",
                "message_template": "{name} - {AppointmentDate} at {ClinicPublicName} - {DoctorName}",
            },
        }
        sniper = _make_sniper_without_init(config)
        providers = sniper._setup_providers()

        mock_response = MagicMock(status_code=200)
        with patch("luxmed_sniper.requests.post", return_value=mock_response) as mock_post:
            providers[0](_make_locator(), _make_appointment())

        assert "Pediatra" in mock_post.call_args.kwargs["data"]
        mock_response.raise_for_status.assert_called_once()

    def test_slack_supports_template_formatting(self) -> None:
        config = {
            "luxmedsniper": {"notification_provider": ["slack"]},
            "slack": {
                "api_token": "xoxb-test",
                "channel": "#visits",
                "message_template": "{name} - {AppointmentDate} at {ClinicPublicName} - {DoctorName}",
            },
        }
        fake_client = MagicMock()
        fake_slack_sdk = types.ModuleType("slack_sdk")
        fake_slack_sdk.WebClient = MagicMock(return_value=fake_client)  # type: ignore[attr-defined]

        sniper = _make_sniper_without_init(config)
        with patch.dict(sys.modules, {"slack_sdk": fake_slack_sdk}):
            providers = sniper._setup_providers()
            providers[0](_make_locator(), _make_appointment())

        assert "Pediatra" in fake_client.chat_postMessage.call_args.kwargs["text"]

    def test_telegram_supports_locator_name_in_template(self) -> None:
        config = {
            "luxmedsniper": {"notification_provider": ["telegram"]},
            "telegram": {
                "tele_conf_path": "telegram.conf",
                "message_template": "{name} - {AppointmentDate} at {ClinicPublicName} - {DoctorName}",
            },
        }
        fake_send = MagicMock()
        fake_telegram_send = types.ModuleType("telegram_send")
        fake_telegram_send.send = fake_send  # type: ignore[attr-defined]

        sniper = _make_sniper_without_init(config)
        with patch.dict(sys.modules, {"telegram_send": fake_telegram_send}):
            providers = sniper._setup_providers()
            providers[0](_make_locator(), _make_appointment())

        assert "Pediatra" in fake_send.call_args.kwargs["messages"][0]


class TestParseVisitsNewPortal:
    def test_parses_standard_visit_and_filters_by_doctor_and_clinic(self) -> None:
        payload = {
            "termsForService": {
                "termsForDays": [
                    {
                        "terms": [
                            {
                                "dateTimeFrom": "2026-05-10T09:30:00",
                                "clinicId": 100,
                                "clinicGroupId": 10,
                                "clinic": "LX Warszawa - Centrum",
                                "serviceId": 7409,
                                "doctor": {
                                    "id": 500,
                                    "academicTitle": "lek.",
                                    "firstName": "Jan",
                                    "lastName": "Kowalski",
                                },
                            },
                            {
                                "dateTimeFrom": "2026-05-10T10:00:00",
                                "clinicId": 101,
                                "clinicGroupId": 11,
                                "clinic": "LX Warszawa - Mokotów",
                                "serviceId": 7409,
                                "doctor": {
                                    "id": 501,
                                    "academicTitle": "dr",
                                    "firstName": "Anna",
                                    "lastName": "Nowak",
                                },
                            },
                        ]
                    }
                ]
            }
        }
        response = MagicMock()
        response.json.return_value = payload

        locator = DoctorLocator.model_validate({"id": "1*7409*10*500", "name": "Pediatra"})
        appointments = LuxMedSniper._parse_visits_new_portal(response, locator)

        assert len(appointments) == 1
        assert appointments[0].DoctorName == "lek. Jan Kowalski"
        assert appointments[0].ClinicPublicName == "LX Warszawa - Centrum"
        assert appointments[0].service_id == 7409

    def test_parses_visit_without_doctor_id(self) -> None:
        payload = {
            "termsForService": {
                "termsForDays": [
                    {
                        "terms": [
                            {
                                "dateTimeFrom": "2026-05-10T08:00:00",
                                "clinicId": 100,
                                "clinicGroupId": 10,
                                "clinic": "LX Kraków - Wadowicka 8W",
                                "serviceId": 9001,
                                "doctor": {
                                    "id": None,
                                    "academicTitle": None,
                                    "firstName": None,
                                    "lastName": None,
                                },
                            }
                        ]
                    }
                ]
            }
        }
        response = MagicMock()
        response.json.return_value = payload

        appointments = LuxMedSniper._parse_visits_new_portal(response, _make_locator())
        assert len(appointments) == 1
        assert "None" not in appointments[0].DoctorName
        assert appointments[0].DoctorName == "Brak lekarza"

    def test_parses_visit_with_none_doctor_name_fields(self) -> None:
        payload = {
            "termsForService": {
                "termsForDays": [
                    {
                        "terms": [
                            {
                                "dateTimeFrom": "2026-05-10T08:00:00",
                                "clinicId": 100,
                                "clinicGroupId": 10,
                                "clinic": "LX Kraków - Wadowicka 8W",
                                "serviceId": 9001,
                                "doctor": {
                                    "id": 0,
                                    "academicTitle": None,
                                    "firstName": None,
                                    "lastName": None,
                                },
                            }
                        ]
                    }
                ]
            }
        }
        response = MagicMock()
        response.json.return_value = payload

        appointments = LuxMedSniper._parse_visits_new_portal(response, _make_locator())
        assert len(appointments) == 1
        assert "None" not in appointments[0].DoctorName

    def test_filters_by_clinic_id_as_well_as_clinic_group_id(self) -> None:
        payload = {
            "termsForService": {
                "termsForDays": [
                    {
                        "terms": [
                            {
                                "dateTimeFrom": "2026-05-10T08:00:00",
                                "clinicId": 100,
                                "clinicGroupId": 10,
                                "clinic": "LX Kraków - Wadowicka 8W",
                                "serviceId": 9001,
                                "doctor": None,
                            }
                        ]
                    }
                ]
            }
        }
        response = MagicMock()
        response.json.return_value = payload

        locator_by_clinic_id = DoctorLocator.model_validate({"id": "1*9001*100*-1", "name": "Krew"})
        appointments = LuxMedSniper._parse_visits_new_portal(response, locator_by_clinic_id)
        assert len(appointments) == 1
        assert appointments[0].clinic_id == 100
        assert appointments[0].DoctorName == "Brak lekarza"


class TestHttpSessionAndRetries:
    def test_request_reauthenticates_once_on_401(self) -> None:
        sniper = _make_sniper_without_init({})
        sniper.session = MagicMock()
        sniper._log_in = MagicMock()

        resp_401 = MagicMock(status_code=401, headers={})
        resp_200 = MagicMock(status_code=200, headers={})
        sniper.session.request.side_effect = [resp_401, resp_200]

        result = sniper._request("GET", "https://example.test/terms")

        assert result is resp_200
        sniper._log_in.assert_called_once()
        assert sniper.session.request.call_count == 2
        assert sniper.session.request.call_args.kwargs["timeout"] == LuxMedSniper.DEFAULT_TIMEOUT

    def test_request_backs_off_on_429_and_retries(self) -> None:
        sniper = _make_sniper_without_init({})
        sniper.session = MagicMock()

        resp_429 = MagicMock(status_code=429, headers={"Retry-After": "2"})
        resp_200 = MagicMock(status_code=200, headers={})
        sniper.session.request.side_effect = [resp_429, resp_200]

        with patch("luxmed_sniper.time.sleep") as mock_sleep:
            result = sniper._request("GET", "https://example.test/terms")

        assert result is resp_200
        mock_sleep.assert_called_once_with(2.0)

    def test_work_reuses_existing_sniper_instance(self) -> None:
        mock_sniper = MagicMock(spec=LuxMedSniper)
        work(mock_sniper)
        mock_sniper.check.assert_called_once()

"""The configuration file names the answering Model."""

from __future__ import annotations

import pytest

from owe_answering_engine.agent import DEFAULT_MODEL, answering_model
from owe_index import ConfigError


def _config(tmp_path, monkeypatch, text: str) -> None:
    path = tmp_path / "owe.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("OWE_CONFIG", str(path))


def test_without_a_file_the_model_is_the_one_the_live_service_runs(monkeypatch):
    monkeypatch.delenv("OWE_CONFIG", raising=False)
    assert answering_model() == DEFAULT_MODEL == "gemini-2.5-flash"


def test_the_file_names_the_answering_model(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, '[answering]\nmodel = "another-answering-model"\n')
    assert answering_model() == "another-answering-model"


def test_a_file_that_names_no_answering_model_keeps_the_default(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, "[page_selection]\npage_cap = 10\n")
    assert answering_model() == DEFAULT_MODEL


def test_a_provider_adk_cannot_serve_is_refused(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, '[answering]\nprovider = "someone-else"\n')
    with pytest.raises(ConfigError, match="can use only 'google-genai'"):
        answering_model()

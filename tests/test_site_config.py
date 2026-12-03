"""Tests for site_config.py — this install's name and address (site.json).

Covers the fallback contract config() promises: a missing file, unreadable
JSON, or a missing/non-string key all resolve to the neutral default, never
an exception, since every page builder calls this on each render.
"""
from __future__ import annotations

import json

import site_config


def test_configured_name_and_address(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps({"name": "Acme", "address": "team.example.com"}))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.config() == {"name": "Acme", "address": "team.example.com"}


def test_file_absent_falls_back_to_default(tmp_path, monkeypatch):
    monkeypatch.setattr(site_config, "CONFIG", tmp_path / "does-not-exist.json")
    assert site_config.config() == {"name": "Orient", "address": None}


def test_malformed_json_falls_back_to_default(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text("not json")
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.config() == {"name": "Orient", "address": None}


def test_non_object_json_falls_back_to_default(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps(["not", "an", "object"]))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.config() == {"name": "Orient", "address": None}


def test_missing_keys_fall_back_individually(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps({"name": "Acme"}))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.config() == {"name": "Acme", "address": None}


def test_non_string_keys_fall_back_to_default(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps({"name": 7, "address": ["team.example.com"]}))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.config() == {"name": "Orient", "address": None}


def test_address_or_name_prefers_address(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps({"name": "Acme", "address": "team.example.com"}))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.address_or_name() == "team.example.com"


def test_address_or_name_falls_back_to_name_when_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(site_config, "CONFIG", tmp_path / "does-not-exist.json")
    assert site_config.address_or_name() == "Orient"


def test_footer_substrate_with_and_without_address(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps({"name": "Acme", "address": "team.example.com"}))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.footer_substrate() == "Acme substrate · team.example.com"

    monkeypatch.setattr(site_config, "CONFIG", tmp_path / "does-not-exist.json")
    assert site_config.footer_substrate() == "Orient substrate"


def test_footer_name_with_and_without_address(tmp_path, monkeypatch):
    cfgfile = tmp_path / "site.json"
    cfgfile.write_text(json.dumps({"name": "Acme", "address": "team.example.com"}))
    monkeypatch.setattr(site_config, "CONFIG", cfgfile)
    assert site_config.footer_name() == "Acme · team.example.com"

    monkeypatch.setattr(site_config, "CONFIG", tmp_path / "does-not-exist.json")
    assert site_config.footer_name() == "Orient"

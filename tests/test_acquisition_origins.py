"""International origin must survive trades and later re-signings."""
from datetime import date

import pytest

import acquisition


def test_original_signing_is_not_replaced_by_purchase_price_or_new_club(monkeypatch):
    events = {1: [
        {'date': date(1956, 2, 17), 'kind': 'trade', 'to': 6, 'gave_cash': 155000},
        {'date': date(1954, 8, 21), 'kind': 'intl', 'to': 1, 'bonus': 26107},
        {'date': date(1956, 3, 1), 'kind': 'fa', 'to': 6, 'bonus': 7000},
    ]}
    monkeypatch.setattr(acquisition, '_load', lambda slug: events)
    assert acquisition.international_origins('ppl', [1, 99]) == {
        1: {'year': 1954, 'bonus': 26107, 'team_id': 1}}


@pytest.mark.parametrize('bonus', [None, 0, 200011])
def test_missing_zero_and_known_bonuses_stay_distinct(monkeypatch, bonus):
    monkeypatch.setattr(acquisition, '_load', lambda slug: {
        1: [{'date': date(1955, 8, 27), 'kind': 'intl', 'to': 6, 'bonus': bonus}]})
    assert acquisition.international_origins('ppl', [1])[1]['bonus'] == bonus


def test_drafted_or_free_agent_player_is_not_assumed_to_be_international(monkeypatch):
    monkeypatch.setattr(acquisition, '_load', lambda slug: {
        1: [{'date': date(1955, 7, 1), 'kind': 'draft_signing', 'to': 6, 'bonus': 30000}],
        2: [{'date': date(1955, 8, 1), 'kind': 'fa', 'to': 6, 'bonus': 5000}]})
    assert acquisition.international_origins('ppl', [1, 2]) == {}


def test_draft_bonus_matches_original_year_and_team_after_a_trade(monkeypatch):
    monkeypatch.setattr(acquisition, '_load', lambda slug: {
        1: [
            {'date': date(1956, 5, 2), 'kind': 'fa', 'to': 6, 'bonus': 7000},
            {'date': date(1954, 6, 24), 'kind': 'draft_signing', 'to': 5, 'bonus': 8500},
            {'date': date(1955, 6, 24), 'kind': 'draft_signing', 'to': 5, 'bonus': 99000},
            {'date': date(1954, 6, 24), 'kind': 'draft_signing', 'to': 6, 'bonus': 88000},
        ]})
    assert acquisition.draft_signing_bonuses('ppl', {1: (1954, 5)}) == {1: 8500}


@pytest.mark.parametrize('bonus', [None, 0, 22000])
def test_draft_bonus_keeps_unknown_distinct_from_zero(monkeypatch, bonus):
    monkeypatch.setattr(acquisition, '_load', lambda slug: {
        1: [{'date': date(1955, 6, 27), 'kind': 'draft_signing', 'to': 13, 'bonus': bonus}]})
    assert acquisition.draft_signing_bonuses('ppl', {1: (1955, 13)}) == {1: bonus}


def test_draft_bonus_does_not_fill_pre_gm_or_unreported_history(monkeypatch):
    monkeypatch.setattr(acquisition, '_load', lambda slug: {
        1: [{'date': date(1953, 6, 1), 'kind': 'draft_signing', 'to': 6, 'bonus': 10000}]})
    assert acquisition.draft_signing_bonuses('ppl', {1: (1953, 6), 2: (1954, 6), 3: (1954, None)}) == {}

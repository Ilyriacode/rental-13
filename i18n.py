"""
i18n.py — Sistemi i përkthimit server-side për EkoRent
========================================================
Vendose pranë app.py.
Përdorim në app.py:
    from i18n import t, get_lang, load_translations
    load_translations()          # thirr një herë pas app = Flask(...)

Në route:
    flash(t('msg.dates_taken'))
    subject = t('email.confirm.subject').format(car=car_name, **kwargs)

Në email builder:
    L = t_all(lang)              # merr të gjitha stringet për gjuhën
    L['email.row.car']           # -> "Makina" / "Car" / "Auto"
"""

import json
import os
from flask import session

SUPPORTED_LANGS = ['sq', 'en', 'it']
DEFAULT_LANG     = 'sq'

_translations: dict = {}


def load_translations(path: str = None) -> None:
    """Ngarko translations.json një herë kur starton app."""
    global _translations
    if path is None:
        path = os.path.join(os.path.dirname(__file__), 'translations.json')
    with open(path, 'r', encoding='utf-8') as f:
        _translations = json.load(f)


def get_lang() -> str:
    """Merr gjuhën aktuale nga Flask session."""
    try:
        lang = session.get('lang', DEFAULT_LANG)
        return lang if lang in SUPPORTED_LANGS else DEFAULT_LANG
    except RuntimeError:
        # Jashtë kontekstit të request-it (p.sh. CLI, test)
        return DEFAULT_LANG


def t(key: str, lang: str = None, **kwargs) -> str:
    """
    Kthe tekstin e përkthyer për çelësin dhe gjuhën e dhënë.

    Shembuj:
        t('msg.fill_all')                       # gjuha nga session
        t('msg.fill_all', lang='en')            # gjuha e dhënë
        t('email.confirm.subject',
          car='BMW X5', **{'from': '2026-03-20', 'to': '2026-03-25'})
    """
    if lang is None:
        lang = get_lang()
    if lang not in SUPPORTED_LANGS:
        lang = DEFAULT_LANG

    lang_dict     = _translations.get(lang, {})
    fallback_dict = _translations.get(DEFAULT_LANG, {})

    text = lang_dict.get(key) or fallback_dict.get(key) or key

    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass
    return text


def t_all(lang: str = None) -> dict:
    """
    Kthe të gjitha stringet për një gjuhë si dict.
    E dobishme për email builder-ët:
        L = t_all(res_lang)
        subject = L.get('email.confirm.subject', '').format(...)
    """
    if lang is None:
        lang = get_lang()
    if lang not in SUPPORTED_LANGS:
        lang = DEFAULT_LANG

    base   = dict(_translations.get(DEFAULT_LANG, {}))
    overlay = _translations.get(lang, {})
    base.update(overlay)
    return base


def t_email(lang: str) -> dict:
    """
    Shortcut — kthe vetëm çelësat 'email.*' dhe 'svc.*' dhe 'loc.*'
    për gjuhën e dhënë. Rekomandohet për email builder-ët.
    """
    all_keys = t_all(lang)
    return {k: v for k, v in all_keys.items()
            if k.startswith(('email.', 'svc.', 'loc.'))}
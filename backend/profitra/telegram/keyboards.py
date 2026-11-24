"""Telegram main menu and control keyboards."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

MENU = (
    ("Dashboard", "menu:dashboard"),
    ("Portfolio", "menu:portfolio"),
    ("Markets", "menu:markets"),
    ("Market Scanner", "menu:scanner"),
    ("AI Activity", "menu:activity"),
    ("Strategies", "menu:strategies"),
    ("Risk Management", "menu:risk"),
    ("Trade History", "menu:trades"),
    ("Performance", "menu:performance"),
    ("Settings", "menu:settings"),
    ("Emergency Stop", "menu:stop"),
)


def main_menu() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=label, callback_data=data)] for label, data in MENU
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def confirmation(action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Confirm", callback_data=f"confirm:{action}"),
        InlineKeyboardButton(text="Cancel", callback_data="confirm:cancel"),
    ]])

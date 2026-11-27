"""Telegram main menu and control keyboards."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

MENU = (
    ("Режим", "menu:mode"),
    ("Статус", "menu:status"),
    ("Баланс", "menu:balance"),
    ("Портфель", "menu:portfolio"),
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

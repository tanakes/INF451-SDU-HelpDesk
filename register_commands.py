"""Register Telegram command menus.

Public commands are global; the full list is registered for the staff group so
/reset_deadlines and other advisor commands show up in that chat's UI.
"""
import main

if not main.BOT_TOKEN:
    raise SystemExit("Set BOT_TOKEN before registering commands")

print(main.register_telegram_commands())

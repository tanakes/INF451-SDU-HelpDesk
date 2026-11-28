import httpx

import main

if not main.BOT_TOKEN:
    raise SystemExit("Set BOT_TOKEN before registering commands")

resp = httpx.post(
    main.TELEGRAM_API.format(token=main.BOT_TOKEN, method="setMyCommands"),
    json={"commands": main.BOT_COMMANDS},
    timeout=30,
)
print("Status:", resp.status_code)
print("Body:", resp.text[:500])

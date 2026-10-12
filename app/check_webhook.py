"""Read-only live checks. Does not set/delete webhooks or send bot messages."""

import argparse
import asyncio
from time import perf_counter
import httpx

from .config import Settings


async def check_webhook(settings: Settings, expected_revision: str | None = None) -> bool:
    if settings.webhook_configuration_errors() or not settings.telegram_bot_token:
        print("FAIL: run python -m app.check_runtime and correct .env first.")
        return False
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            started = perf_counter()
            response = await client.get(settings.public_base_url.rstrip("/") + "/health")
            response.raise_for_status()
            health = response.json()
            if not isinstance(health, dict):
                raise ValueError("Invalid health response")
            print(f"HTTPS health round trip: {(perf_counter() - started) * 1000:.0f} ms")
            database_ms = health.get("database_ms")
            if isinstance(database_ms, (int, float)) and not isinstance(database_ms, bool):
                print(f"Service -> database (pool + SELECT 1): {database_ms:.0f} ms")
                if database_ms >= 200:
                    print("WARNING: database round trips are slow. Check database region and pool load; /start also uses the database.")
            else:
                print("Database timing unavailable: deploy the timing-enabled build to measure it on the Service.")
            if not (health.get("status") == "ok" and health.get("mode") == "webhook"
                    and health.get("delivery") == "stream" and health.get("workers") == "embedded"):
                print("FAIL: /health is not the integrated webhook + stream application.")
                return False
            if expected_revision and health.get("revision") != expected_revision:
                print("FAIL: /health reports an older/different build. Restart the correct Service.")
                return False
            started = perf_counter()
            response = await client.get(f"https://api.telegram.org/bot{settings.telegram_bot_token}/getWebhookInfo")
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Invalid Telegram response")
            if not result.get("ok"):
                print("FAIL: Telegram rejected getWebhookInfo; verify the token.")
                return False
            info = result["result"]
            if not isinstance(info, dict):
                raise ValueError("Invalid webhook information")
            print(f"This checker -> Telegram round trip: {(perf_counter() - started) * 1000:.0f} ms")
            if info.get("url") != settings.webhook_url:
                print("FAIL: Telegram webhook URL does not match PUBLIC_BASE_URL + WEBHOOK_PATH.")
                return False
            print(f"Pending Telegram updates: {info.get('pending_update_count', 0)}")
            if info.get("last_error_date"):
                print("WARNING: Telegram has a recorded delivery error; it may be historical. Send a test link and check again.")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        # Exceptions may contain a bot-token URL; never print them.
        print("FAIL: HTTPS health/Telegram check failed. Check Site, TLS, Service logs and network access.")
        return False
    print("OK: HTTPS health, embedded workers and registered webhook URL. No test message was sent.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-revision")
    args = parser.parse_args()
    try:
        settings = Settings()
    except ValueError:
        raise SystemExit("FAIL: invalid .env configuration (values withheld).") from None
    raise SystemExit(0 if asyncio.run(check_webhook(settings, args.expected_revision)) else 1)


if __name__ == "__main__":
    main()

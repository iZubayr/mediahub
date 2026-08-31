"""Restart only the configured AlwaysData webhook service, using its API.

Invoked by deploy.sh on the server; --check validates config without network.
Keep deployment credentials in .env.deploy, never in Git or command arguments.
"""

import argparse
import asyncio
import httpx
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DeploySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env.deploy", extra="ignore")
    token: SecretStr = Field(alias="ALWAYSDATA_API_TOKEN")
    account: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", alias="ALWAYSDATA_ACCOUNT")
    service_id: int = Field(gt=0, alias="ALWAYSDATA_SERVICE_ID")


async def restart(settings: DeploySettings) -> bool:
    auth = (f"{settings.token.get_secret_value()} account={settings.account}", "")
    url = f"https://api.alwaysdata.com/v1/service/{settings.service_id}/"
    try:
        async with httpx.AsyncClient(timeout=30, auth=auth) as client:
            # Refuse to restart an unrelated service or the old polling command.
            response = await client.get(url)
            response.raise_for_status()
            service = response.json()
            command = service.get("command", "")
            if service.get("is_disabled") or "-m app.webhook" not in command:
                print("FAIL: selected Service is disabled or its command is not python -m app.webhook. Configure it in the panel first.")
                return False
            response = await client.post(url + "restart/")
            response.raise_for_status()
    except (httpx.HTTPError, ValueError, TypeError):
        print("FAIL: AlwaysData restart request failed; credentials and responses were withheld.")
        return False
    print("AlwaysData webhook Service restart requested.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        settings = DeploySettings()
        if not settings.token.get_secret_value().strip():
            raise ValueError("Missing API token")
    except ValueError:
        raise SystemExit("FAIL: configure ALWAYSDATA_API_TOKEN, ALWAYSDATA_ACCOUNT and ALWAYSDATA_SERVICE_ID in .env.deploy. Or restart manually in the panel.") from None
    if args.check:
        print("Deployment configuration present; no restart requested.")
        return
    raise SystemExit(0 if asyncio.run(restart(settings)) else 1)


if __name__ == "__main__":
    main()

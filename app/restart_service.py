"""Restart only the configured AlwaysData webhook service, using its API.

Invoked by deploy.sh on the server; --check validates config without network.
Keep deployment credentials in .env.deploy, never in Git or command arguments.
"""

import argparse
import asyncio
from pathlib import PurePosixPath
import re
import shlex

import httpx
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


DEPLOY_VARIABLES = (
    "ALWAYSDATA_API_TOKEN",
    "ALWAYSDATA_ACCOUNT",
    "ALWAYSDATA_SERVICE_ID",
)


class DeploySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env.deploy", extra="ignore")
    token: SecretStr = Field(alias="ALWAYSDATA_API_TOKEN")
    account: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", alias="ALWAYSDATA_ACCOUNT")
    service_id: int = Field(gt=0, alias="ALWAYSDATA_SERVICE_ID")

    @field_validator("token")
    @classmethod
    def token_must_not_be_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API token must not be blank")
        return value


def _is_webhook_command(command: object) -> bool:
    """Accept a Python module invocation, without shell wrappers or other modes."""
    if not isinstance(command, str):
        return False
    try:
        arguments = shlex.split(command)
    except ValueError:
        return False
    if not arguments or not re.fullmatch(r"python(?:3(?:\.\d+)?)?", PurePosixPath(arguments[0]).name):
        return False
    index = 1
    while index < len(arguments):
        argument = arguments[index]
        if argument == "-m":
            return arguments[index + 1:] == ["app.webhook"]
        if argument in {"-W", "-X"}:
            if index + 1 >= len(arguments):
                return False
            index += 2
        elif re.fullmatch(r"-[bBdEiIOPqsSuvx]+", argument) or (
            argument.startswith(("-W", "-X")) and len(argument) > 2
        ):
            index += 1
        else:
            return False
    return False


async def restart(settings: DeploySettings) -> bool:
    auth = (f"{settings.token.get_secret_value()} account={settings.account}", "")
    url = f"https://api.alwaysdata.com/v1/service/{settings.service_id}/"
    operation = "service lookup"
    try:
        async with httpx.AsyncClient(timeout=30, auth=auth) as client:
            # Refuse to restart an unrelated service or the old polling command.
            response = await client.get(url)
            response.raise_for_status()
            service = response.json()
            if not isinstance(service, dict):
                print("FAIL: AlwaysData service lookup returned an invalid response; credentials and responses were withheld.")
                return False
            command = service.get("command", "")
            if service.get("is_disabled") or not _is_webhook_command(command):
                print("FAIL: selected Service is disabled or its command is not python -m app.webhook. Configure it in the panel first.")
                return False
            operation = "service restart"
            response = await client.post(url + "restart/")
            response.raise_for_status()
    except httpx.HTTPStatusError as error:
        print(f"FAIL: AlwaysData {operation} failed (HTTP {error.response.status_code}); credentials and responses were withheld.")
        return False
    except (httpx.HTTPError, ValueError, TypeError):
        print(f"FAIL: AlwaysData {operation} failed; credentials and responses were withheld.")
        return False
    print("AlwaysData webhook Service restart requested.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        settings = DeploySettings()
    except ValidationError as error:
        invalid = {
            item["loc"][0]
            for item in error.errors(include_input=False, include_context=False)
            if item["loc"]
        }
        names = ", ".join(name for name in DEPLOY_VARIABLES if name in invalid) or ", ".join(DEPLOY_VARIABLES)
        raise SystemExit(f"FAIL: missing or invalid deployment settings: {names}. Configure them in .env.deploy, or restart manually in the panel.") from None
    except ValueError:
        raise SystemExit("FAIL: configure ALWAYSDATA_API_TOKEN, ALWAYSDATA_ACCOUNT and ALWAYSDATA_SERVICE_ID in .env.deploy. Or restart manually in the panel.") from None
    if args.check:
        print("Deployment configuration present; no restart requested.")
        return
    raise SystemExit(0 if asyncio.run(restart(settings)) else 1)


if __name__ == "__main__":
    main()

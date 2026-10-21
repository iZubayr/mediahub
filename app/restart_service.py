"""Restart the configured AlwaysData webhook Site or legacy Service via API.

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
    "ALWAYSDATA_SITE_ID",
    "ALWAYSDATA_SERVICE_ID",
)


class DeploySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env.deploy", extra="ignore")
    token: SecretStr = Field(alias="ALWAYSDATA_API_TOKEN")
    account: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", alias="ALWAYSDATA_ACCOUNT")
    site_id: int | None = Field(default=None, gt=0, alias="ALWAYSDATA_SITE_ID")
    service_id: int | None = Field(default=None, gt=0, validate_default=True, alias="ALWAYSDATA_SERVICE_ID")

    @field_validator("service_id")
    @classmethod
    def target_is_required(cls, value: int | None, info) -> int | None:
        if value is None and info.data.get("site_id") is None:
            raise ValueError("Configure ALWAYSDATA_SITE_ID or ALWAYSDATA_SERVICE_ID")
        return value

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
    # The Site in .env.deploy takes precedence over old Service GitHub Secrets.
    resource = "site" if settings.site_id is not None else "service"
    target_id = settings.site_id if settings.site_id is not None else settings.service_id
    url = f"https://api.alwaysdata.com/v1/{resource}/{target_id}/"
    operation = f"{resource} lookup"
    try:
        async with httpx.AsyncClient(timeout=30, auth=auth) as client:
            # Refuse to restart an unrelated service or the old polling command.
            response = await client.get(url)
            response.raise_for_status()
            service = response.json()
            if not isinstance(service, dict):
                print(f"FAIL: AlwaysData {resource} lookup returned an invalid response; credentials and responses were withheld.")
                return False
            command = service.get("command", "")
            if (service.get("is_disabled") or not _is_webhook_command(command)
                    or (resource == "site" and service.get("type") != "user_program")):
                print(f"FAIL: selected {resource} is not an enabled webhook application. Configure python -m app.webhook in the panel first.")
                return False
            operation = f"{resource} restart"
            response = await client.post(url + "restart/")
            response.raise_for_status()
    except httpx.HTTPStatusError as error:
        print(f"FAIL: AlwaysData {operation} failed (HTTP {error.response.status_code}); credentials and responses were withheld.")
        return False
    except (httpx.HTTPError, ValueError, TypeError):
        print(f"FAIL: AlwaysData {operation} failed; credentials and responses were withheld.")
        return False
    print(f"AlwaysData webhook {resource} restart requested.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        settings = DeploySettings()
    except ValidationError as error:
        aliases = {"site_id": "ALWAYSDATA_SITE_ID", "service_id": "ALWAYSDATA_SERVICE_ID"}
        invalid = {
            aliases.get(item["loc"][0], item["loc"][0])
            for item in error.errors(include_input=False, include_context=False)
            if item["loc"]
        }
        names = ", ".join(name for name in DEPLOY_VARIABLES if name in invalid) or ", ".join(DEPLOY_VARIABLES)
        raise SystemExit(f"FAIL: missing or invalid deployment settings: {names}. Configure them in .env.deploy, or restart manually in the panel.") from None
    except ValueError:
        raise SystemExit("FAIL: configure API credentials and a webhook Site or Service ID in .env.deploy. Or restart manually in the panel.") from None
    if args.check:
        print("Deployment configuration present; no restart requested.")
        return
    raise SystemExit(0 if asyncio.run(restart(settings)) else 1)


if __name__ == "__main__":
    main()

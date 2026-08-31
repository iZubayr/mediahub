"""Polling was removed. Use python -m app.webhook for the integrated server."""


def main():
    raise SystemExit("Polling is disabled. Change the AlwaysData command to: python -m app.webhook (see DEPLOY_ALWAYSDATA.md).")


if __name__ == "__main__":
    main()

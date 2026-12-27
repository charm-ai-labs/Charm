"""Run one approved example inside a managed custom job. No supplier keys are needed."""

from argparse import ArgumentParser
from uuid import UUID

from charm import managed


def run(service: str, value: str, operation: UUID) -> int:
    """Return only a result size. Do not print provider content or follow links."""
    if service in {"tavily", "brave", "serper"}:
        return len(managed.search(value, provider=service, operation=operation))
    if service == "firecrawl":
        return len(managed.read_page(value, operation=operation))
    if service == "browserless":
        return len(managed.render_page(value, operation=operation))
    if service == "jigsawstack":
        return len(managed.sentiment(value, operation=operation))
    raise ValueError("Unknown service")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "service", choices=["tavily", "brave", "serper", "firecrawl", "browserless", "jigsawstack"]
    )
    parser.add_argument("value", help="Non-sensitive text or an approved public HTTPS page")
    parser.add_argument(
        "operation", type=UUID, help="Unique UUID4 saved by the caller for this operation"
    )
    args = parser.parse_args()
    print(run(args.service, args.value, args.operation))

"""Validate provider plans against the PostgreSQL billing configuration."""


def matches_monthly_plan(provider, provider_id, plan):
    item = provider.get("item") or {}
    return (
        provider_id.startswith("plan_")
        and provider.get("id") == provider_id
        and provider.get("period") == "monthly"
        and provider.get("interval") == 1
        and item.get("amount") == plan["amount"]
        and item.get("currency") == plan["currency"]
    )

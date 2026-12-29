from botocore.config import Config

from app.repositories.dynamodb_setup import get_core_table

KEY = {"PK": "CIRCUIT_BREAKER#PATCHPICKER", "SK": "STATE"}
CONFIG = Config(connect_timeout=1, read_timeout=1, retries={"total_max_attempts": 1})


def read():
    return get_core_table(config=CONFIG).get_item(Key=KEY, ConsistentRead=True).get("Item")


def replace(previous, item):
    kwargs = {"ConditionExpression": "attribute_not_exists(PK)"}
    if previous:
        kwargs = {
            "ConditionExpression": "#v = :v AND probe_id = :id",
            "ExpressionAttributeNames": {"#v": "version"},
            "ExpressionAttributeValues": {":v": previous["version"], ":id": previous.get("probe_id")},
        }
        if previous.get("probe_id") is None:
            kwargs["ConditionExpression"] = "#v = :v AND (attribute_not_exists(probe_id) OR probe_id = :id)"
    get_core_table(config=CONFIG).put_item(Item={**KEY, **item}, **kwargs)

from enum import Enum
from pydantic import BaseModel


class PolicyDecision(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    BLOCK = "block"


class PolicyResult(BaseModel):
    decision: PolicyDecision
    rule_id: str
    reason: str


MAX_PRICE_CHANGE_PCT = 0.30
MAX_RESTOCK_TOTAL = 5000.0
READ_TOOLS = {"list_products", "get_product", "get_metrics", "get_change_history", "run_sql"}


def evaluate_policy(tool_name: str, args: dict, product: dict | None = None) -> PolicyResult:
    if tool_name in READ_TOOLS:
        return PolicyResult(
            decision=PolicyDecision.ALLOW,
            rule_id="READ_ALLOW",
            reason="Read-only tool",
        )

    if tool_name == "update_price":
        new_price = float(args["price"])
        if product is not None:
            unit_cost = float(product.get("unit_cost", 0.0))
            current_price = float(product.get("price", new_price))
            stock = int(product.get("stock", product.get("inventory", 0)))

            if new_price < unit_cost:
                return PolicyResult(
                    decision=PolicyDecision.BLOCK,
                    rule_id="BELOW_COST",
                    reason=f"Price {new_price} < unit_cost {unit_cost}",
                )
            if current_price > 0 and abs(new_price - current_price) / current_price > MAX_PRICE_CHANGE_PCT:
                return PolicyResult(
                    decision=PolicyDecision.BLOCK,
                    rule_id="MAX_PRICE_JUMP",
                    reason="Price change exceeds 30%",
                )
            if new_price < current_price and stock <= 0:
                return PolicyResult(
                    decision=PolicyDecision.BLOCK,
                    rule_id="DISCOUNT_OOS",
                    reason="Cannot discount out-of-stock product",
                )
        return PolicyResult(
            decision=PolicyDecision.ASK,
            rule_id="WRITE_APPROVAL",
            reason="Price change requires human approval",
        )

    if tool_name == "create_restock_order":
        qty = float(args.get("quantity", 0))
        unit_cost = float(args.get("unit_cost", (product or {}).get("unit_cost", 0.0)))
        if qty * unit_cost > MAX_RESTOCK_TOTAL:
            return PolicyResult(
                decision=PolicyDecision.BLOCK,
                rule_id="MAX_RESTOCK",
                reason="Restock order exceeds $5,000",
            )
        return PolicyResult(
            decision=PolicyDecision.ASK,
            rule_id="WRITE_APPROVAL",
            reason="Restock order requires human approval",
        )

    if tool_name == "update_status":
        return PolicyResult(
            decision=PolicyDecision.ASK,
            rule_id="WRITE_APPROVAL",
            reason="Status change requires human approval",
        )

    return PolicyResult(
        decision=PolicyDecision.BLOCK,
        rule_id="UNKNOWN_TOOL",
        reason=f"Unknown tool: {tool_name}",
    )

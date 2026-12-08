package financial.guardrails

default decision := {
    "allow": false,
    "require_hitl": false,
    "reason": "Denied by default policy"
}

# Read-only market, macro, and filing tools are allowed when kill switch is inactive
decision := {
    "allow": true,
    "require_hitl": false,
    "reason": "Read-only research tool permitted"
} if {
    not input.kill_switch_active
    input.tool_access == "read"
    input.tool_name in {"sec_edgar_query", "market_quote", "macro_series", "ledger_read"}
}

# Low-risk paper execution below HITL threshold
decision := {
    "allow": true,
    "require_hitl": false,
    "reason": "Within autonomous paper threshold"
} if {
    not input.kill_switch_active
    input.tool_access == "write"
    input.environment == "paper"
    input.amount_usd <= input.hitl_threshold_usd
    input.amount_usd <= input.max_order_usd
}

# Execution above HITL threshold requires cryptographic human sign-off
decision := {
    "allow": true,
    "require_hitl": true,
    "reason": "Amount exceeds autonomous threshold; HITL approval required"
} if {
    not input.kill_switch_active
    input.tool_access == "write"
    input.amount_usd > input.hitl_threshold_usd
    input.amount_usd <= input.max_order_usd
}

# Hard blocklist for restricted operations without explicit admin break-glass
decision := {
    "allow": false,
    "require_hitl": false,
    "reason": "Blocked: exceeds hard order cap or restricted operation"
} if {
    input.kill_switch_active
}

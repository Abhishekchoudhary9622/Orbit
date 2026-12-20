"""Risk classification and approval policy for desktop and task actions."""
from dataclasses import dataclass
from typing import Literal

RiskLevel = Literal["low", "medium", "high"]

HIGH_RISK_TERMS = frozenset({
    "pay", "payment", "purchase", "buy", "checkout", "transfer", "wire", "bank",
    "send email", "send mail", "send message", "send", "submit application", "submit",
    "publish", "deploy", "force push", "delete", "remove", "erase", "destroy",
    "format disk", "rmdir", "remove-item", "reg delete", "shutdown", "restart pc",
    "confirm order", "place order", "withdraw", "trade", "sign out", "logout",
    "password", "passwd", "api key", "secret", "recovery code", "token", "credential",
    "drop table", "truncate", "uninstall", "wipe",
})

MEDIUM_RISK_TERMS = frozenset({
    "rename", "move file", "edit", "modify", "overwrite", "save as", "replace",
    "fill", "form", "upload", "install", "write file", "draft", "compose",
})

LOW_RISK_TOOLS = frozenset({
    "open_app", "open_folder", "open_file", "focus_window", "activate_hwnd", "close_window",
    "set_window_state", "system_volume",
    "open_url", "find_files", "read_screen", "describe_screen", "inspect_ui",
    "scroll", "navigate_tab",
})

MEDIUM_RISK_TOOLS = frozenset({
    "click", "click_element", "type_text", "press_key", "hotkey",
    "fill_form", "rename_file", "move_file", "edit_document", "draft_email",
})

HIGH_RISK_TOOLS = frozenset({
    "send_email", "delete_file", "run_command", "shell", "purchase", "submit_form",
})


@dataclass(slots=True, frozen=True)
class RiskAssessment:
    level: RiskLevel
    reason: str
    requires_approval: bool


def classify_action_risk(
    action_type: str,
    target: str = "",
    reason: str = "",
    text: str = "",
    safe_auto_clicks: bool = False,
) -> RiskAssessment:
    """Classify risk into low / medium / high and determine approval requirement."""
    kind = (action_type or "").lower().strip()
    haystack = " ".join([kind, target, reason, text]).casefold()

    for term in HIGH_RISK_TERMS:
        if term in haystack:
            return RiskAssessment(
                level="high",
                reason=f"High-risk operation detected ('{term}'). Explicit user approval is required.",
                requires_approval=True,
            )

    if kind in HIGH_RISK_TOOLS:
        return RiskAssessment(
            level="high",
            reason=f"Tool '{kind}' is classified as high risk and always requires explicit approval.",
            requires_approval=True,
        )

    for term in MEDIUM_RISK_TERMS:
        if term in haystack:
            return RiskAssessment(
                level="medium",
                reason=f"Medium-risk change detected ('{term}'). Review before executing.",
                requires_approval=True,
            )

    if kind == "scroll":
        return RiskAssessment(
            level="low",
            reason="Low-risk scrolling action.",
            requires_approval=not safe_auto_clicks,
        )

    if kind == "click":
        return RiskAssessment(
            level="low" if safe_auto_clicks else "medium",
            reason="Low-risk click (safe auto-execution enabled)." if safe_auto_clicks else "Click action requires review while manual approval is enabled.",
            requires_approval=not safe_auto_clicks,
        )

    if kind in LOW_RISK_TOOLS:
        return RiskAssessment(
            level="low",
            reason=f"Low-risk navigation/observation action ('{kind}').",
            requires_approval=False,
        )

    if kind in MEDIUM_RISK_TOOLS:
        return RiskAssessment(
            level="medium",
            reason=f"Action '{kind}' modifies desktop or input state and requires review.",
            requires_approval=True,
        )

    return RiskAssessment(
        level="medium",
        reason="Unclassified action requires user review.",
        requires_approval=True,
    )
